# Copyright(C) 2026 Advanced Micro Devices, Inc. All rights reserved.
# SPDX-License-Identifier: MIT

"""Microsoft Graph HTTP client.

Exists as its own layer for one reason: Graph returns
``429 ApplicationThrottled`` readily when an agent issues parallel mail calls,
and the upstream skill client responds to any HTTP error by printing to stderr
and calling ``sys.exit(1)``. Inside a scheduled briefing that is fatal -- it
takes down every other source along with it.

Here a 429 is a wait, a 5xx is a bounded retry, and anything else is an
exception the connector layer turns into a per-source status.
"""

from __future__ import annotations

import math
import time
from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from threading import Lock
from typing import Any

import httpx

from ...auth.graph_auth import GraphAuth
from ...diagnostics import endpoint_label, failure, record
from ...errors import AuthError, RateLimited, UpstreamError
from ...events import emit
from ...net.tls import ssl_context

GRAPH_BASE = "https://graph.microsoft.com/v1.0"

RETRY_STATUS = frozenset({429, 500, 502, 503, 504})
MAX_ATTEMPTS = 5
MAX_BACKOFF_S = 30.0
SYNC_SHORT_RETRY_S = 1.0

_SYNC_RETRY_ACTIVE: ContextVar[bool] = ContextVar("graph_sync_retry_active", default=False)
_SYNC_RETRY_SOURCE: ContextVar[str | None] = ContextVar("graph_sync_retry_source", default=None)
_DEFERRED_UNTIL: dict[str, float] = {}
_DEFERRED_LOCK = Lock()


@contextmanager
def sync_retry_scope(source: str | None = None) -> Iterator[None]:
    """Apply the short Graph outage budget while one sync operation runs.

    A nested connector keeps its outer account-scoped source. That makes a
    Retry-After defer exactly that account/source pair, even though
    ``AccountConnector`` calls ``safe_fetch`` again for its inner connector.
    """
    active_token = _SYNC_RETRY_ACTIVE.set(True)
    source_token = None
    if source and _SYNC_RETRY_SOURCE.get() is None:
        source_token = _SYNC_RETRY_SOURCE.set(source)
    try:
        yield
    finally:
        if source_token is not None:
            _SYNC_RETRY_SOURCE.reset(source_token)
        _SYNC_RETRY_ACTIVE.reset(active_token)


def sync_deferred_error() -> UpstreamError | None:
    """Return a source's live Retry-After deferral, expiring stale entries."""
    if not _SYNC_RETRY_ACTIVE.get():
        return None
    source = _SYNC_RETRY_SOURCE.get()
    if source is None:
        return None
    now = time.monotonic()
    with _DEFERRED_LOCK:
        expired = [key for key, until in _DEFERRED_UNTIL.items() if until <= now]
        for key in expired:
            del _DEFERRED_UNTIL[key]
        until = _DEFERRED_UNTIL.get(source)
    if until is None:
        return None
    return UpstreamError("graph", 503, "retry deferred until the next eligible sync")


def _defer_current_source(delay_s: float) -> None:
    """Remember a long 503 Retry-After only for the active sync source."""
    source = _SYNC_RETRY_SOURCE.get()
    if source is None:
        return
    until = time.monotonic() + delay_s
    with _DEFERRED_LOCK:
        _DEFERRED_UNTIL[source] = max(_DEFERRED_UNTIL.get(source, 0.0), until)


class GraphClient:
    """Synchronous Graph client with throttle-aware retry."""

    def __init__(self, auth: GraphAuth | None = None, *, base_url: str = GRAPH_BASE) -> None:
        self._auth = auth or GraphAuth()
        self._base = base_url.rstrip("/")

    @property
    def auth(self) -> GraphAuth:
        return self._auth

    def _sleep_for(self, attempt: int, retry_after: str | None) -> float:
        if retry_after:
            try:
                # Honour the server's own number over our guess: it reflects the
                # actual throttle window.
                delay = float(retry_after)
            except ValueError:
                try:
                    until = parsedate_to_datetime(retry_after)
                    # HTTP's legacy asctime form omits a zone but means UTC.
                    if until.tzinfo is None:
                        until = until.replace(tzinfo=UTC)
                    delay = (until - datetime.now(UTC)).total_seconds()
                    delay = max(0.0, delay)
                except (TypeError, ValueError, OverflowError):
                    delay = -1.0
            if math.isfinite(delay) and delay >= 0:
                return delay
        return min(2.0**attempt, MAX_BACKOFF_S)

    def request(
        self,
        method: str,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        json_body: Any = None,
        extra_headers: dict[str, str] | None = None,
    ) -> Any:
        """Call Graph. Returns parsed JSON, or ``{}`` for an empty body."""
        url = path if path.startswith("http") else f"{self._base}{path}"
        last: Exception | None = None
        server_503_retries = 0

        deferred = sync_deferred_error()
        if deferred is not None:
            raise deferred

        for attempt in range(MAX_ATTEMPTS):
            # Re-read each attempt: a long backoff can outlive the token, and
            # access_token() refreshes transparently.
            headers = {
                "Authorization": f"Bearer {self._auth.access_token()}",
                "Accept": "application/json",
                **(extra_headers or {}),
            }
            started = time.monotonic()
            metadata: dict[str, Any] = {
                "method": method if method in {"GET", "POST", "PATCH", "PUT", "DELETE"} else "?",
                "endpoint": endpoint_label(url),
                "attempt": attempt + 1,
            }
            try:
                response = httpx.request(
                    method,
                    url,
                    params=params,
                    json=json_body,
                    headers=headers,
                    verify=ssl_context(),
                    timeout=60,
                )
            except httpx.HTTPError as exc:
                metadata["duration_ms"] = round((time.monotonic() - started) * 1000)
                last = UpstreamError("graph", 0, str(exc))
                if attempt == MAX_ATTEMPTS - 1:
                    failure("graph.failed", exc, **metadata)
                    raise last from exc
                delay = self._sleep_for(attempt, None)
                record(
                    "graph.request", **metadata, outcome="retry", delay_s=delay,
                    exception_type=type(exc).__name__,
                )
                time.sleep(delay)
                continue

            metadata["duration_ms"] = round((time.monotonic() - started) * 1000)
            metadata["status"] = response.status_code
            if response.status_code < 400:
                if attempt:
                    record("graph.request", **metadata, outcome="recovered")
                if not response.content:
                    return {}
                try:
                    return response.json()
                except ValueError:
                    return {"raw": response.text}

            if response.status_code in (401, 403):
                # Not retryable: the token is bad or the scope is denied, and
                # both need a human.
                record("graph.request", **metadata, outcome="failed")
                raise AuthError(
                    "graph",
                    f"Graph returned {response.status_code}: {response.text[:200]}",
                    remedy="Run `cos auth graph` to sign in again.",
                )

            upstream = UpstreamError("graph", response.status_code, response.text[:300])
            retry_delay: float | None = None
            if _SYNC_RETRY_ACTIVE.get() and response.status_code == 504:
                record("graph.request", **metadata, outcome="failed")
                emit("graph.deferred", status=504, attempt=attempt + 1)
                raise upstream

            if _SYNC_RETRY_ACTIVE.get() and response.status_code == 503:
                retry_delay = self._sleep_for(0, response.headers.get("Retry-After"))
                if retry_delay > SYNC_SHORT_RETRY_S:
                    _defer_current_source(retry_delay)
                    record("graph.request", **metadata, outcome="failed", delay_s=retry_delay)
                    emit("graph.deferred", status=503, attempt=attempt + 1, delay_s=retry_delay)
                    raise upstream
                if server_503_retries >= 1:
                    record("graph.request", **metadata, outcome="failed")
                    emit("graph.deferred", status=503, attempt=attempt + 1)
                    raise upstream
                server_503_retries += 1

            if response.status_code not in RETRY_STATUS or attempt == MAX_ATTEMPTS - 1:
                record("graph.request", **metadata, outcome="failed")

            if response.status_code in RETRY_STATUS and attempt < MAX_ATTEMPTS - 1:
                delay = (
                    retry_delay
                    if retry_delay is not None
                    else self._sleep_for(attempt, response.headers.get("Retry-After"))
                )
                record("graph.request", **metadata, outcome="retry", delay_s=delay)
                emit(
                    "graph.throttled",
                    status=response.status_code,
                    attempt=attempt + 1,
                    delay_s=delay,
                )
                time.sleep(delay)
                last = upstream
                continue

            if response.status_code == 429:
                raise RateLimited("graph", None, response.text[:300])
            error_code = None
            if response.status_code == 404:
                try:
                    payload = response.json()
                except ValueError:
                    payload = None
                if isinstance(payload, dict) and isinstance(payload.get("error"), dict):
                    code = payload["error"].get("code")
                    if isinstance(code, str):
                        error_code = code
            raise UpstreamError(
                "graph",
                response.status_code,
                response.text[:300],
                code=error_code,
            )

        raise last or UpstreamError("graph", 0, "request failed")

    def get(self, path: str, **kwargs: Any) -> Any:
        return self.request("GET", path, **kwargs)

    def download(self, path: str, *, timeout: float = 300.0) -> bytes:
        """Raw bytes from a content endpoint.

        Separate from ``request`` rather than a flag on it, because almost
        nothing it does is right for a file. ``request`` sends
        ``Accept: application/json`` and parses the reply -- handed a 40 MB
        PowerPoint it would decode the whole thing as text and return
        ``{"raw": "PK\\x03\\x04..."}``, which looks like a successful call.

        Redirects are followed: ``/content`` answers 302 to a pre-signed
        storage URL, and that URL must be fetched **without** the
        Authorization header, since it carries its own credentials and some
        storage backends reject a request that presents both.

        One attempt. The retry loop in ``request`` re-sends the whole body on
        a timeout, which for a large download means transferring it twice to
        recover from being slow once; a failed download costs its document a
        pass and is tried again on the next sync.
        """
        url = path if path.startswith("http") else f"{self._base}{path}"
        deferred = sync_deferred_error()
        if deferred is not None:
            raise deferred
        # `httpx.get`, not an `httpx.Client`, and that is not a style choice.
        # Every `no_network` fixture in the test suite patches `httpx.get` and
        # `httpx.post`; a client instance built here goes round all of them,
        # which is how a test run came to download 176 real documents.
        response = httpx.get(
            url,
            headers={"Authorization": f"Bearer {self._auth.access_token()}"},
            verify=ssl_context(),
            timeout=timeout,
            follow_redirects=True,
        )
        if response.status_code in (401, 403):
            raise AuthError(
                "graph",
                f"Graph returned {response.status_code} for a download",
                remedy="Run `cos auth graph` to sign in again.",
            )
        if _SYNC_RETRY_ACTIVE.get() and response.status_code == 503:
            delay = self._sleep_for(0, response.headers.get("Retry-After"))
            if delay > SYNC_SHORT_RETRY_S:
                _defer_current_source(delay)
                record(
                    "graph.download",
                    endpoint=endpoint_label(url),
                    status=response.status_code,
                    outcome="failed",
                    delay_s=delay,
                )
                emit("graph.deferred", status=503, attempt=1, delay_s=delay)
        if response.status_code >= 400:
            raise UpstreamError("graph", response.status_code, response.text[:300])
        return bytes(response.content)

    def post(self, path: str, **kwargs: Any) -> Any:
        return self.request("POST", path, **kwargs)

    def paged(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        max_items: int = 200,
    ) -> list[dict[str, Any]]:
        """Follow ``@odata.nextLink`` up to ``max_items``.

        Bounded on purpose: an unbounded follow is how a wide-scope morning
        turns into thousands of calls against a throttled API.
        """
        items, _ = self.paged_with_status(
            path, params=params, extra_headers=extra_headers, max_items=max_items
        )
        return items

    def paged_with_status(
        self,
        path: str,
        *,
        params: dict[str, Any] | None = None,
        extra_headers: dict[str, str] | None = None,
        max_items: int = 200,
    ) -> tuple[list[dict[str, Any]], bool]:
        """Return a bounded page set and whether it stopped before the end."""
        items: list[dict[str, Any]] = []
        page = self.get(path, params=params, extra_headers=extra_headers)
        truncated = False
        while True:
            items.extend(page.get("value", []))
            next_link = page.get("@odata.nextLink")
            if len(items) >= max_items:
                truncated = len(items) > max_items or bool(next_link)
                break
            if not next_link:
                break
            page = self.get(next_link, extra_headers=extra_headers)
        return items[:max_items], truncated

    # -- identity ---------------------------------------------------------

    def me(self) -> dict[str, Any]:
        return dict(
            self.get(
                "/me",
                params={"$select": "id,displayName,mail,userPrincipalName,jobTitle"},
            )
        )

    def mailbox_timezone(self) -> str:
        """The mailbox's own timezone.

        Requested rather than assumed: Graph returns calendar times in UTC by
        default, and a bare "14:00" reported as local is wrong by the offset.
        """
        try:
            settings = self.get("/me/mailboxSettings")
            return str(settings.get("timeZone") or "UTC")
        except (AuthError, UpstreamError):
            return "UTC"
